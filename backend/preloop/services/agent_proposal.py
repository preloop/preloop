"""Let the agent store a private draft of a public issue, and nothing more.

The draft goes through the same scan, signature and review as one the person
writes. The agent may add that the gap looks small enough for a pull request.
Whether one is prepared is the person's choice in the review. No tool of the
agent can confirm anything, and this module contacts nobody.
"""

from typing import Any
from uuid import UUID, uuid4

from fastapi import HTTPException
from fastmcp.exceptions import ToolError
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import flow_conversation
from preloop.services import agent_verdict, contribution_run


def propose(
    db: Session,
    user: models.User,
    conversation_id: UUID,
    turn: int,
    title: str,
    description: str,
    implement: bool = False,
) -> dict[str, Any]:
    """Store one draft for the person to read, change, submit or discard.

    Args:
        db: A session whose transaction this call commits.
        user: The person the draft belongs to.
        conversation_id: The conversation with the verdict behind it.
        turn: The admitted turn number.
        title: The proposed title, one line.
        description: The proposed text.
        implement: The agent judges the gap small and clear enough that a
            pull request could implement it. The review then offers one
            beside the issue.

    Returns:
        That a draft exists, and how much of it the person has to look at.

    Raises:
        ToolError: No checked verdict allows it, this turn already stored
            one, or the draft cannot be reviewed on this installation.
    """
    if not agent_verdict.may_propose(db, conversation_id):
        raise ToolError(
            "A public issue needs a not found verdict from preloop_assess in "
            "this conversation, or a partly served one, after the public issues "
            "were searched. Look the missing part up and assess it now, then "
            "call this again."
        )
    try:
        state = contribution_run.access(db, user, conversation_id)
        # The agent's drafts count against the person's day like their own.
        contribution_run.room(db, user)
        row = models.Contribution(
            id=uuid4(),
            account_id=user.account_id,
            user_id=user.id,
            conversation_id=conversation_id,
            status="draft",
            review={
                "private_run": None,
                "prepared_by": "agent",
                "suggested": "pull" if implement else None,
            },
        )
        # A draft is an issue. Nothing is published, funded or run here.
        contribution_run.preview(
            db,
            user,
            row,
            state,
            contribution_run.Resources(),
            " ".join(title.split()),
            description,
            "issue",
        )
    except HTTPException as exc:
        raise ToolError(str(exc.detail)) from exc
    findings = len(row.review["blocked"]), len(row.review["flagged"])
    if not flow_conversation.count_turn(
        db, conversation_id, turn, "proposals", limit=1
    ):
        db.rollback()
        raise ToolError("This turn already stored a draft. The person reads it first.")
    db.commit()
    return {
        "status": "draft_stored",
        "blocked_passages": findings[0],
        "names_to_decide": findings[1],
        "note": (
            "Only the person can see the draft. They review it, change it and "
            "decide whether it is published. Nothing was published."
        ),
    }
