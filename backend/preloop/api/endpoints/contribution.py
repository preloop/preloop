"""Human-only review of the exact words approved for public disclosure."""

import re
from typing import Annotated, Any, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from preloop.api.auth import get_current_active_user
from preloop.models import models
from preloop.models.crud import contribution
from preloop.models.db.session import get_db_session
from preloop.services import builtin_conversation as agent, contribution_run as runs
from preloop.services.contribution_adapters import configured
from preloop.services.contribution_publisher import Kind
from preloop.services.contribution_status import project

router = APIRouter(prefix="/contribution", tags=["Preloop agent"])
DB = Annotated[Session, Depends(get_db_session)]


def human(
    response: Response,
    authorization: str = Header(default=""),
    current_user: models.User = Depends(get_current_active_user),
) -> models.User:
    """Deny runtime tokens, delegated identities and automation."""
    agent.human(current_user, authorization)
    response.headers["Cache-Control"] = "private, no-store"
    return current_user


Owner = Annotated[models.User, Depends(human)]


def policy(request: Request) -> runs.Funding:
    """Use only the installation's local adapter. No runtime can select it."""
    return configured(request.app).resources


class Words(BaseModel):
    """Only the public text, its kind and how it gets there are editable."""

    model_config = ConfigDict(extra="forbid")
    title: str = Field(min_length=1, max_length=180)
    description: str = Field(min_length=1, max_length=12000)
    kind: Kind = "issue"
    # An issue goes to GitHub's own form, or is published here as the person.
    via: Literal["browser", "person"] = "browser"
    # Names from the account the person chose to leave in the public text.
    keep: list[Annotated[str, Field(min_length=1, max_length=255)]] = Field(
        default_factory=list, max_length=200
    )
    # The GitHub account the person publishes under. GitHub has to name the
    # same one before anything is written.
    login: str | None = Field(default=None, max_length=40)
    # The person confirms it is another account than the last time.
    other_account: bool = False


class Draft(Words):
    """A private draft tied to a conversation, with no imported transcript."""

    conversation_id: UUID
    private_run: UUID | None = None


class ContributionReview(BaseModel):
    """One previously displayed server revision."""

    model_config = ConfigDict(extra="forbid")
    revision: str = Field(pattern=r"^[a-f0-9]{64}$")


TAB_SECRET = "X-Contribution-Secret"
_TAB_SECRET = re.compile(r"[A-Za-z0-9_-]{43,128}")


def tab_secret(request: Request) -> str | None:
    """Read the random key that only the person's open tab holds.

    The code GitHub is asked with is stored encrypted with it, so only a
    request from that tab can go on with an authorisation. It is read here
    and not declared as a parameter, so that it is in no place a request is
    described from.

    Args:
        request: The request of the person's tab.

    Returns:
        The key, or nothing when the request carries none that has its form.
    """
    secret = request.headers.get(TAB_SECRET) or ""
    return secret if _TAB_SECRET.fullmatch(secret) else None


class Edit(Words, ContributionReview):
    """An edit invalidates every earlier preview."""


def owned(
    db: Session, user: models.User, request_id: UUID, *, lock: bool = False
) -> tuple[models.Contribution, dict[str, Any]]:
    """Authorize the owner at every step including retries."""
    row = contribution.get(db, request_id, user, lock=lock)
    if not row:
        raise HTTPException(404, runs.MISSING)
    return row, runs.access(db, user, row.conversation_id, lock=lock)


def _save(
    request: Request,
    db: Session,
    user: models.User,
    row: models.Contribution,
    state: dict[str, Any],
    body: Words,
) -> dict[str, Any]:
    """Return only the saved, signed preview."""
    runs.preview(
        db,
        user,
        row,
        state,
        policy(request)(user, state["model_id"]),
        body.title,
        body.description,
        body.kind,
        body.keep,
        body.via,
        body.login,
        body.other_account,
    )
    view = project(row, user)
    db.commit()
    return view


@router.post("/drafts")
def propose_contribution(
    request: Request, body: Draft, db: DB, user: Owner
) -> dict[str, Any]:
    """Review public text privately. Reserve nothing."""
    state = runs.access(db, user, body.conversation_id)
    runs.room(db, user)
    if body.private_run:
        original = contribution.get(db, body.private_run, user)
        if (
            not original
            or original.conversation_id != body.conversation_id
            or original.status != "private_code"
        ):
            raise HTTPException(409, runs.REVIEW)
    row = models.Contribution(
        review={"private_run": str(body.private_run) if body.private_run else None},
        id=uuid4(),
        account_id=user.account_id,
        user_id=user.id,
        conversation_id=body.conversation_id,
        status="draft",
    )
    return _save(request, db, user, row, state, body)


@router.put("/drafts/{request_id}")
def edit_contribution(
    request_id: UUID, request: Request, body: Edit, db: DB, user: Owner
) -> dict[str, Any]:
    """Require a fresh preview for any changed title, text, path or kept name."""
    row, state = owned(db, user, request_id, lock=True)
    if row.revision != body.revision or runs.expire(db, row):
        raise HTTPException(409, runs.REVIEW)
    if row.status == runs.CHANGE_READY:
        # The run was made for these words. Only the names kept in the
        # changed files can still be decided.
        if (body.title, body.kind) != (row.review["title"], "pull"):
            raise HTTPException(409, runs.REVIEW)
        runs.keep_in_change(db, user, row, body.keep, body.login, body.other_account)
        view = project(row, user)
        db.commit()
        return view
    if row.status != "draft":
        raise HTTPException(409, runs.REVIEW)
    return _save(request, db, user, row, state, body)


@router.post("/drafts/{request_id}/cancel")
def cancel_contribution(
    request_id: UUID, body: ContributionReview, db: DB, user: Owner
) -> dict[str, str]:
    """Discard private text and make the reviewed revision unusable.

    While GitHub waits for the person's code, cancelling only stops the wait:
    the approved text or change stays for another try.
    """
    row, _ = owned(db, user, request_id, lock=True)
    if row.revision != body.revision:
        raise HTTPException(409, runs.REVIEW)
    if row.status == runs.AUTHORIZING:
        runs.cancel_authorization(db, row)
        return {"status": row.status}
    if row.status == runs.CHANGE_READY:
        # The files go. The words stay beside the outcome.
        runs.discard(db, row, "discarded")
        return {"status": "discarded"}
    if row.status != "draft":
        raise HTTPException(409, runs.REVIEW)
    runs.discard(db, row, "cancelled")
    return {"status": "cancelled"}


@router.post("/drafts/{request_id}/confirm")
def confirm_contribution(
    request_id: UUID,
    request: Request,
    body: ContributionReview,
    db: DB,
    user: Owner,
) -> dict[str, Any]:
    """Authorize only the single operation the person reviewed."""
    row, state = owned(db, user, request_id, lock=True)
    if row.status in {"cancelled", "expired"} or runs.expire(db, row):
        raise HTTPException(409, runs.REVIEW)
    provider = policy(request)
    if runs.confirm(
        db, user, row, body.revision, state, provider(user, state["model_id"])
    ):
        runs.advance(db, request_id, provider)
        runs.authorize(db, request_id, provider, tab_secret(request))
    current, _ = owned(db, user, request_id)
    return project(current, user, tab_secret(request))


class IssueLink(BaseModel):
    """The link of the issue the person submitted on GitHub."""

    model_config = ConfigDict(extra="forbid")
    url: str = Field(min_length=1, max_length=200)


@router.post("/{request_id}/link")
def report_contribution_link(
    request_id: UUID, body: IssueLink, db: DB, user: Owner
) -> dict[str, Any]:
    """Keep a pasted issue link beside the approved text. Read nothing."""
    row, _ = owned(db, user, request_id, lock=True)
    runs.report_link(db, row, body.url)
    return project(row, user)
