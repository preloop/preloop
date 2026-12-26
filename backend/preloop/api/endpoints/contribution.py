"""Human-only review of the exact words approved for public disclosure."""

from typing import Annotated, Any
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, StrictBool
from sqlalchemy.orm import Session

from preloop.api.auth import get_current_active_user
from preloop.models import models
from preloop.models.crud import contribution
from preloop.models.db.session import get_db_session
from preloop.services import builtin_conversation as agent, contribution_run as runs
from preloop.services.contribution_adapters import configured
from preloop.services.contribution_publisher import Kind
from preloop.services.contribution_status import project, reconcile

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
    """Only plain text and explicit consent to credit are editable."""

    model_config = ConfigDict(extra="forbid")
    title: str = Field(min_length=1, max_length=180)
    description: str = Field(min_length=1, max_length=12000)
    credit: StrictBool = False
    kind: Kind = "pull"
    # Names from the account the person chose to leave in the public text.
    keep: list[Annotated[str, Field(min_length=1, max_length=255)]] = Field(
        default_factory=list, max_length=200
    )


class Draft(Words):
    """A private draft tied to a conversation, with no imported transcript."""

    conversation_id: UUID
    private_run: UUID | None = None


class ContributionReview(BaseModel):
    """One previously displayed server revision."""

    model_config = ConfigDict(extra="forbid")
    revision: str = Field(pattern=r"^[a-f0-9]{64}$")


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
        body.credit,
        body.kind,
        body.keep,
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
    """Require a fresh preview for any changed title, body, destination or credit."""
    row, state = owned(db, user, request_id, lock=True)
    if row.status != "draft" or row.revision != body.revision:
        raise HTTPException(409, runs.REVIEW)
    return _save(request, db, user, row, state, body)


@router.post("/drafts/{request_id}/cancel")
def cancel_contribution(
    request_id: UUID, body: ContributionReview, db: DB, user: Owner
) -> dict[str, str]:
    """Discard private text and make the reviewed revision unusable."""
    row, _ = owned(db, user, request_id, lock=True)
    if row.status != "draft" or row.revision != body.revision:
        raise HTTPException(409, runs.REVIEW)
    row.status = "cancelled"
    row.review = {}
    contribution.save(db, row)
    db.commit()
    return {"status": "cancelled"}


@router.post("/drafts/{request_id}/confirm")
def confirm_contribution(
    request_id: UUID, request: Request, body: ContributionReview, db: DB, user: Owner
) -> dict[str, Any]:
    """Authorize only the single operation the person reviewed."""
    row, state = owned(db, user, request_id, lock=True)
    if row.status == "cancelled":
        raise HTTPException(409, runs.REVIEW)
    provider = policy(request)
    if runs.confirm(
        db, user, row, body.revision, state, provider(user, state["model_id"])
    ):
        if runs.advance(db, request_id, provider):
            reconcile(db, request_id, configured(request.app))
    current, _ = owned(db, user, request_id)
    return project(current, user)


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
