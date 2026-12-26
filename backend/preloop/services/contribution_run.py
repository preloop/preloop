"""Private review, funding and idempotent public contribution dispatch."""

import hmac
import re
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol
from urllib.parse import quote as quote_text, urlencode
from uuid import UUID, uuid4

from fastapi import HTTPException
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import (
    access_request,
    contribution,
    contribution_quota as quota,
    flow_conversation,
    governance_review,
)
from preloop.services import (
    builtin_conversation as agent,
    contribution_publisher as public,
    contribution_text,
)
from preloop.services.agent_holds import digest

REVIEW = "Review the change again."
PRIVATE = "Remove the highlighted private text."
# An issue the person submits on GitHub's own form, as themselves.
BROWSER = "browser"
HANDED_OVER = "handed_over"
KEEP = "Remove or keep each highlighted name."
# A link longer than this is cut off by some browsers and by GitHub.
MAX_LINK = 6000
ISSUE_LINK = re.compile(
    r"https://github\.com/preloop/preloop/issues/(\d{1,9})/?(?:#[\w-]*)?"
)
MISSING = "This draft belongs to another person or an account you left."


@dataclass(frozen=True)
class Resources:
    """Trusted local configuration, never supplied by a client or a model."""

    publisher: public.Publisher | None = None
    runner: public.Runner | None = None
    cloud_cap: int | None = None
    local_runner: str | None = None
    estimate: str | None = None
    budget_allowed: bool = False
    fork_checks_verified: bool = False


class Funding(Protocol):
    """Read local policy only. The selected runner must enforce its own budget."""

    def __call__(self, user: models.User, model_id: UUID) -> Resources: ...


def unavailable(user: models.User, model_id: UUID) -> Resources:
    """No installation implicitly enables publication, funding or a worker."""
    return Resources()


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


def credit_line(user: models.User) -> str | None:
    """Never infer attribution from an address, login or account."""
    name = user.full_name or ""
    if not re.fullmatch(r"[^\W\d_]+(?:[ '’-][^\W\d_]+){0,5}", name) or len(name) > 80:
        return None
    return "Credit to " + name


def funding(
    db: Session,
    user: models.User,
    state: dict[str, Any],
    resources: Resources,
    kind: public.Kind,
    now: datetime,
) -> dict[str, Any]:
    """Quote current hosting and eligibility without reserving or calling upstream."""
    mode = governance_review.deployment_mode()
    reason = None
    quote: dict[str, Any] = {"mode": mode}
    if kind == "pull":
        if mode == "cloud":
            quote.update(
                quota.balance(
                    db, user.account_id, now.date().replace(day=1), resources.cloud_cap
                )
            )
            if not quote["remaining"]:
                reason = "cap" if quote["cap"] is not None else "unknown_cap"
        else:
            quote.update(
                model=state["model"],
                runner=resources.local_runner,
                estimate=resources.estimate if state["can_cost"] else None,
            )
            if not resources.local_runner:
                reason = "runner"
            elif resources.budget_allowed is not True:
                reason = "budget"
        if not reason and (
            not resources.runner or resources.fork_checks_verified is not True
        ):
            reason = "runner"
    if not reason and not resources.publisher:
        if kind == "issue":
            # The person submits it on GitHub themselves. Nothing is sent
            # from here, so nothing has to be configured or funded.
            quote["path"] = BROWSER
        else:
            reason = "publisher"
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


def browser_findings(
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
    base = f"https://github.com/{public.REPOSITORY}/issues/new?"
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
    match = ISSUE_LINK.fullmatch(url.strip())
    if row.status != HANDED_OVER:
        raise HTTPException(409, REVIEW)
    if not match:
        raise HTTPException(
            422, f"Paste a link that starts with github.com/{public.REPOSITORY}/issues/"
        )
    row.result = {**row.result, "reported": int(match[1])}
    contribution.save(db, row)
    db.commit()


def signature(row: models.Contribution) -> str:
    """Bind the final UTF-8 bytes, quote, operation key, identity and expiry."""
    return digest(
        [
            "contribution.v1",
            str(row.id),
            str(row.account_id),
            str(row.user_id),
            str(row.conversation_id),
            row.expires_at.astimezone(UTC).isoformat(),
            row.review,
        ]
    )


def validate(text: dict[str, Any], user: models.User, state: dict[str, Any]) -> None:
    """Rescan before admission and dispatch. A changed credit requires review."""
    if "repository" in text and (
        text["repository"] != public.REPOSITORY
        or text["bot"] != public.BOT
        or text["fork"] != (public.FORK if text["kind"] == "pull" else None)
    ):
        raise HTTPException(409, REVIEW)
    private = private_words(user, state)
    if (
        "\n" in text["title"]
        or not public.safe_text(text["title"], private)
        or not public.safe_text(text["description"], private)
        or any(
            re.search(r"(?im)^\s*credit\s+to\b", text[field])
            for field in ("title", "description")
        )
    ):
        raise HTTPException(422, PRIVATE)
    credit = text["credit"]
    if credit and credit != credit_line(user):
        raise HTTPException(409, REVIEW)
    if text["body"] != text["description"] + ("\n\n" + credit if credit else ""):
        raise HTTPException(409, REVIEW)


def preview(
    db: Session,
    user: models.User,
    row: models.Contribution,
    state: dict[str, Any],
    resources: Resources,
    title: str,
    description: str,
    credit: bool,
    kind: public.Kind,
    keep: Sequence[str] = (),
) -> None:
    """Replace a private draft. Each edit invalidates every earlier review."""
    now = datetime.now(UTC)
    private_run = row.review.get("private_run")
    if private_run and kind != "issue":
        raise HTTPException(409, "Private code requires a separate public issue.")
    quoted = funding(db, user, state, resources, kind, now)
    if quoted.get("path") == BROWSER:
        _browser_preview(db, user, row, state, title, description, keep, quoted, now)
        return
    line = credit_line(user) if credit else None
    if credit and not line:
        raise HTTPException(422, "A public credit name is unavailable.")
    description = description.replace("\r\n", "\n").replace("\r", "\n")
    text = dict(
        title=title,
        description=description,
        credit=line,
        body=description + ("\n\n" + line if line else ""),
    )
    validate(text, user, state)
    row.expires_at = now + timedelta(minutes=15)
    row.review = dict(
        **text,
        private_run=private_run,
        repository=public.REPOSITORY,
        bot=public.BOT,
        fork=public.FORK if kind == "pull" else None,
        kind=kind,
        key=uuid4().hex,
        scope=state["revision"],
        funding=quoted,
    )
    row.revision = signature(row)
    contribution.save(db, row)


def _browser_preview(
    db: Session,
    user: models.User,
    row: models.Contribution,
    state: dict[str, Any],
    title: str,
    description: str,
    keep: Sequence[str],
    quoted: dict[str, Any],
    now: datetime,
) -> None:
    """Sign a draft for GitHub's own form, with what still stands in its way.

    A draft with blocked text is stored so the person can see and fix it. It
    cannot be confirmed. Only names that are really in the text can be kept.
    """
    description = description.replace("\r\n", "\n").replace("\r", "\n")
    text = {"title": title, "description": description}
    blocked, flagged = browser_findings(db, user, state, text)
    wanted = {name.lower() for name in keep}
    row.expires_at = now + timedelta(minutes=15)
    row.review = dict(
        **text,
        credit=None,
        body=description,
        private_run=row.review.get("private_run"),
        prepared_by=row.review.get("prepared_by", "person"),
        repository=public.REPOSITORY,
        bot=None,
        fork=None,
        kind="issue",
        key=uuid4().hex,
        scope=state["revision"],
        funding=quoted,
        blocked=[asdict(item) for item in blocked],
        flagged=[asdict(item) for item in flagged],
        keep=[item.text for item in flagged if item.text.lower() in wanted],
    )
    row.revision = signature(row)
    contribution.save(db, row)


def _browser_check(
    db: Session, user: models.User, row: models.Contribution, state: dict[str, Any]
) -> None:
    """Scan the approved bytes again. A new name in the account counts too.

    Raises:
        HTTPException: Something is blocked, or a name was not kept.
    """
    data = row.review
    blocked, flagged = browser_findings(db, user, state, data)
    if blocked or data["body"] != data["description"]:
        raise HTTPException(422, PRIVATE)
    kept = {name.lower() for name in data["keep"]}
    if any(item.text.lower() not in kept for item in flagged):
        raise HTTPException(422, KEEP)


def confirm(
    db: Session,
    user: models.User,
    row: models.Contribution,
    revision: str,
    state: dict[str, Any],
    resources: Resources,
) -> bool:
    """Consume one signed review and commit a durable operation before dispatch."""
    if not hmac.compare_digest(row.revision, revision) or not hmac.compare_digest(
        row.revision, signature(row)
    ):
        raise HTTPException(409, REVIEW)
    if row.confirmed_at:
        return False
    now = datetime.now(UTC)
    data = row.review
    quote = funding(db, user, state, resources, data["kind"], now)
    if (
        row.status != "draft"
        or row.expires_at <= now
        or quote["blocked"]
        or quote != data["funding"]
        or state["revision"] != data["scope"]
    ):
        raise HTTPException(409, REVIEW)
    if quote.get("path") == BROWSER:
        _browser_check(db, user, row, state)
        # The end of what this server does. The person submits it on GitHub.
        row.status, row.confirmed_at = HANDED_OVER, now
        contribution.save(db, row)
        db.commit()
        return False
    validate(data, user, state)
    row.status = "confirmed"
    if data["kind"] == "pull" and quote["mode"] == "cloud":
        if not quota.reserve(
            db, user.account_id, now.date().replace(day=1), quote["cap"]
        ):
            raise HTTPException(409, REVIEW)
        row.status = "reserved"
    row.confirmed_at = now
    contribution.save(db, row)
    db.commit()
    return True


def _finish(db: Session, row: models.Contribution, status: str, **facts: Any) -> None:
    """Commit a checkpoint before crossing either external boundary."""
    row.status = status
    row.result = {**row.result, **facts}
    contribution.save(db, row)
    db.commit()


def _authorize(
    db: Session, row: models.Contribution, policy: Funding
) -> tuple[Resources, tuple[str, ...]]:
    """Stop a queued operation if permission or reviewed resources changed."""
    try:
        user = access_request.member(db, row.account_id, row.user_id, lock=True)
    except LookupError as exc:
        raise HTTPException(403, MISSING) from exc
    state = access(db, user, row.conversation_id, lock=True)
    data = row.review
    resources = policy(user, state["model_id"])
    if row.revision != signature(row) or data["scope"] != state["revision"]:
        raise HTTPException(409, REVIEW)
    validate(data, user, state)
    quote = funding(db, user, state, resources, data["kind"], datetime.now(UTC))
    for field in ("mode", "model", "runner", "estimate", "cap"):
        if quote.get(field) != data["funding"].get(field):
            raise HTTPException(409, REVIEW)
    # A reservation counts against its own balance. It already owns that slot.
    if not resources.publisher or (
        data["kind"] == "pull"
        and (
            not resources.runner
            or resources.fork_checks_verified is not True
            or quote["blocked"] not in (None, "cap")
        )
    ):
        raise HTTPException(409, REVIEW)
    return resources, private_words(user, state)


def public_request(row: models.Contribution) -> public.PublicRequest:
    """Copy the allowlisted public fields from the authenticated review."""
    data = row.review
    return public.PublicRequest(data["key"], data["kind"], data["title"], data["body"])


def advance(db: Session, request_id: UUID, policy: Funding) -> bool:
    """Dispatch once. Reconcile ambiguous outcomes by key, never by resending.

    An operation checkpoint survives a lost response. No database lock is held
    during transport. A second worker may look up the same operation but must
    acquire its lock again before progressing to publication.

    Returns:
        True when the caller can check the independent upstream journal.
    """
    row = contribution.by_operation(db, request_id)
    if not row or row.status not in {"confirmed", "reserved", "running"}:
        return bool(row and row.status in contribution.OBSERVABLE)
    request = public_request(row)
    try:
        resources, _ = _authorize(db, row, policy)
    except HTTPException:
        if not row.result.get("dispatched"):
            quota.settle(db, row, started=False)
            _finish(db, row, "failed")
        return False
    files: tuple[tuple[str, str], ...] = ()
    try:
        if request.kind == "pull":
            runner = resources.runner
            assert runner is not None
            first = not row.result.get("dispatched")
            _finish(db, row, row.status, dispatched=True)
            run = runner.start(request) if first else runner.lookup(request.key)
            if not isinstance(run, public.RunReceipt) or run.key != request.key:
                return False
            row = contribution.by_operation(db, request_id)
            if not row or row.status not in {"confirmed", "reserved", "running"}:
                return False
            if run.state == "refused" and row.status == "running":
                return False
            started = run.state != "refused"
            if run.state in {"refused", "failed", "private_code", "running"}:
                quota.settle(db, row, started=started)
                status = (
                    run.state if run.state in {"private_code", "running"} else "failed"
                )
                _finish(db, row, status, started=started)
                return False
            try:
                resources, private = _authorize(db, row, policy)
            except HTTPException:
                quota.settle(db, row, started=True)
                _finish(db, row, "failed", started=True)
                return False
            quota.settle(db, row, started=True)
            if not public.checked(run, private):
                _finish(db, row, "failed", started=True)
                return False
            files = run.files
        publisher = resources.publisher
        assert publisher is not None
        _finish(
            db,
            row,
            "publication_pending",
            dispatched=True,
            started=request.kind == "pull",
            files_digest=public.files_digest(files),
        )
    except OSError:
        # Only a positive refusal can release a reservation. The owner can
        # look up an ambiguous start without submitting the job again.
        return False
    try:
        publisher.open(request, files)
    except PermissionError:
        # A refusal is definitive only at the separately checkpointed boundary.
        row = contribution.by_operation(db, request_id)
        if row and row.status == "publication_pending":
            _finish(db, row, "failed")
        return False
    except OSError:
        return False
    return True
